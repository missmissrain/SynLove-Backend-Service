"""ModelHub 云端模型反代。

职责：把 /_model/<provider>/... 原样转发到所属服务登记的上游，注入密钥，
并把每次调用的状态、token 与耗时写进 UsageMeter。
注册参数：root 为后台仓库根目录；config 为超时及用量配置；store 为唯一模型仓储。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .UsageMeter import UsageMeter
from kernel.transport.BinaryHttpClient import BinaryHttpClient
from kernel.transport.HttpRejection import HttpRejection


class CloudGateway:
    """按路径前缀转发云端模型请求，密钥只在服务端保存。"""

    def __init__(self, root: str | os.PathLike[str], config: dict[str, Any], store):
        """root 为仓库根；config 只提供代理设置；store 即时解析 provider。"""
        self.root = Path(root).resolve()
        self.cloud = config.get("cloud") or {}
        self.enabled = bool(self.cloud.get("enabled", True))
        self.store = store
        legacy = self.cloud.get("providers")
        if legacy:
            if not isinstance(legacy, dict):
                raise ValueError("旧 cloud.providers 必须是对象，无法迁移")
            registered = {item.get("id") for item in store.models().get("providers", [])}
            missing = sorted(str(name) for name in legacy if name not in registered)
            if missing:
                raise ValueError("旧 cloud.providers 尚未迁入 modelConfig.json：" + ",".join(missing))
            self.legacy_provider_names = sorted(str(name) for name in legacy)
        else:
            self.legacy_provider_names = []
        usage_path = Path(os.environ.get("MODELHUB_USAGE", self.root / "runtime" / "modelHub" / "usage.jsonl"))
        self.meter = UsageMeter(usage_path, int(self.cloud.get("usageRetentionDays", 30)))
        self.timeout = float(self.cloud.get("timeoutSeconds", 600))

    def handle(self, handler: Any) -> bool:
        """尝试按云端路由处理请求；不是云端路径时返回 False。"""
        if not self.enabled:
            return False
        route = handler.path.split("?", 1)[0]
        managed = route in ("/v1/usage", "/v1/cloud/status", "/cloud/status")
        if not managed and not route.startswith("/_model/"):
            return False
        host = handler.headers.get("Host", "").lower()
        host = host.split("]", 1)[0] + "]" if host.startswith("[") else host.split(":", 1)[0]
        if (handler.client_address[0] not in ("127.0.0.1", "::1") or
                host not in ("127.0.0.1", "localhost", "[::1]") or
                handler.headers.get("Origin") or handler.headers.get("Sec-Fetch-Site")):
            return HttpRejection.send(handler, lambda code, value: self._reply_json(handler, code, value),
                                      403, {"ok": False, "error": "模型代理仅开放本机服务"})
        if route == "/v1/usage" and handler.command in ("GET", "HEAD"):
            return self._reply_json(handler, 200, self.meter.summary())
        if route in ("/v1/cloud/status", "/cloud/status") and handler.command == "GET":
            try:
                return self._reply_json(handler, 200, {"ok": True, "providers": sorted(
                    item["id"] for item in self.store.models()["providers"]),
                    "usage": self.meter.summary()["today"]})
            except (OSError, ValueError) as error:
                return self._reply_json(handler, 503, {"ok": False, "error": type(error).__name__})
        if managed:
            return self._reply_json(handler, 405, {"ok": False, "error": "模型管理请求方法无效"})
        parts = handler.path[len("/_model/"):].split("/", 1)
        try:
            if len(parts) != 2 or not parts[1] or any(
                    part in (".", "..") or "%" in part or "\\" in part
                    for part in parts[1].split("?", 1)[0].split("/")):
                raise ValueError("模型代理路径无效")
            name = parts[0]
            provider = self.store.provider(name)
            self._proxy(handler, name, provider["baseURL"] + "/" + parts[1], provider)
        except KeyError:
            self._reply_json(handler, 404, {"ok": False, "error": "模型 provider 未登记"})
        except (OSError, ValueError) as error:
            self._reply_json(handler, 400, {"ok": False, "error": type(error).__name__})
        return True

    def _reply_json(self, handler: Any, code: int, payload: dict[str, Any]) -> bool:
        """输出 JSON 响应并返回 True。"""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler.send_response(code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(data)
        return True

    def _read_body(self, handler: Any) -> bytes:
        """读取请求体，上限 20MB。"""
        if handler.headers.get("Transfer-Encoding"):
            raise ValueError("代理不接受分块请求正文")
        length = int(handler.headers.get("Content-Length") or 0)
        if not 0 <= length <= 20 * 1024 * 1024:
            raise ValueError("代理请求体超过上限")
        body = handler.rfile.read(length) if length else b""
        if len(body) != length:
            raise ValueError("代理请求体不完整")
        return body

    def _proxy(self, handler: Any, name: str, url: str, provider: dict) -> None:
        """转发一次请求，记录状态与用量；失败时返回 502。"""
        body = self._read_body(handler)
        model = ""
        if body and "application/json" in (handler.headers.get("Content-Type") or ""):
            try:
                data = json.loads(body)
                model = str(data.get("model") or "") if isinstance(data, dict) else ""
            except ValueError:
                model = ""
        headers = {"Content-Type": handler.headers.get("Content-Type") or "application/json",
                   "Accept": handler.headers.get("Accept") or "application/json"}
        for header, value in (provider.get("headers") or {}).items():
            if str(header).lower() in ("authorization", "x-api-key", "host", "content-length",
                                       "transfer-encoding", "connection", "cookie"):
                raise ValueError("provider 请求头必须使用所属凭据字段")
            headers[str(header)] = str(value)
        key = provider["apiKey"]
        if provider.get("api") == "anthropic-messages":
            headers["anthropic-version"] = handler.headers.get("anthropic-version") or "2023-06-01"
            if handler.headers.get("anthropic-beta"):
                headers["anthropic-beta"] = handler.headers["anthropic-beta"]
            if key:
                headers["x-api-key"] = key
        elif key:
            headers["Authorization"] = "Bearer " + key

        started = time.time()
        status = 502
        error = ""
        stream = False
        sent = False
        prompt_tokens = 0
        completion_tokens = 0
        try:
            response = BinaryHttpClient("", timeout=self.timeout, headers=headers,
                                        proxy=False, redirect=False).open_response(
                                            url, body=body if body else None,
                                            headers=headers, method=handler.command, accept_errors=True)
            with response:
                status = response.status
                content_type = response.headers.get("Content-Type") or "application/json"
                stream = "text/event-stream" in content_type
                if status >= 300:
                    self._reply_json(handler, status, {"ok": False, "error": "模型上游请求失败",
                                                      "upstreamStatus": status})
                    sent = True
                    raw = b""
                elif stream:
                    handler.send_response(status)
                    handler.send_header("Content-Type", content_type)
                    handler.send_header("Connection", "close")
                    handler.close_connection = True
                    handler.send_header("Cache-Control", "no-cache")
                    handler.end_headers()
                    sent = True
                    while True:
                        chunk = response.read1(4096)
                        if not chunk:
                            break
                        handler.wfile.write(chunk)
                        handler.wfile.flush()
                    raw = b""
                else:
                    raw = response.read()
                    handler.send_response(status)
                    handler.send_header("Content-Type", content_type)
                    handler.send_header("Content-Length", str(len(raw)))
                    handler.end_headers()
                    sent = True
                    handler.wfile.write(raw)
            if raw and "json" in content_type:
                try:
                    payload = json.loads(raw)
                    usage = payload.get("usage") or {}
                    prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
                    completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
                except ValueError:
                    pass
        except Exception as exc:  # noqa: BLE001 - 代理失败要落台账而不是中断服务
            error = type(exc).__name__
            status = status if status != 502 else 502
            try:
                if not sent:
                    self._reply_json(handler, 502, {"ok": False, "error": error})
                else:
                    handler.close_connection = True
            except Exception:
                pass
        self.meter.record(name, model, status, (time.time() - started) * 1000,
                          prompt_tokens, completion_tokens, stream, error)

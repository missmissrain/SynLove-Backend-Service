"""功能：由 Models 服务独占模型候选、凭据和文本/图像推理请求。
实现：只接受 Models 目录登记的 provider/model，按 provider 协议组装请求并返回脱敏文本。
注册参数：store 为 ModelConfigStore；密钥优先取 apiKeyEnv，其次取隔离的 secrets.json。
"""
import base64
import binascii
import json
import os

from kernel.transport.HttpJson import JsonHttpClient, split_url


class ModelInferenceRouter:
    """一次只执行一个候选，调用方保留预算和冷却策略。"""

    def __init__(self, store):
        """store 为 Models 所属配置仓储；不在本类持久保存凭据。"""
        self.store = store

    def infer(self, body):
        """body 含 provider/model/prompt/text/imageBase64/imageMime/maxTokens；校验候选后请求一次模型。"""
        name, model = str(body.get("provider") or ""), str(body.get("model") or "")
        prompt, text = body.get("prompt"), body.get("text")
        image = body.get("imageBase64")
        mime = body.get("imageMime", "image/jpeg")
        tokens = body.get("maxTokens", 700)
        if not name or not model or not isinstance(prompt, str) or not isinstance(text, str):
            raise ValueError("模型推理参数不完整")
        if isinstance(tokens, bool) or not isinstance(tokens, int) or not 1 <= tokens <= 32768:
            raise ValueError("maxTokens 必须是 1 至 32768 的整数")
        if len(prompt) > 50000 or len(text) > 200000 or (image is not None and
                (not isinstance(image, str) or len(image) > 8 * 1024 * 1024)):
            raise ValueError("模型推理输入过大")
        if image is not None:
            if mime not in ("image/jpeg", "image/png", "image/webp"):
                raise ValueError("图像媒体类型无效")
            try:
                image = base64.b64encode(base64.b64decode(image, validate=True)).decode("ascii")
            except binascii.Error as error:
                raise ValueError("图像编码无效") from error
        with self.store.lock:
            config_path, secret_path = self.store._paths()
            cfg = self.store._read(config_path)
            rows = [cfg.get("defaultModel") or {}]
            if (cfg.get("failover") or {}).get("enabled") is not False:
                rows += (cfg.get("failover") or {}).get("order") or []
            provider = (cfg.get("providers") or {}).get(name) or {}
            listed = any(row.get("provider") == name and row.get("model") == model for row in rows)
            installed = any(row.get("id") == model for row in provider.get("models", []))
            if not listed and not installed:
                raise ValueError("模型候选未登记")
            secrets = self.store._read(secret_path, optional=True)
        base = os.environ.get(provider.get("baseURLEnv") or "") or provider.get("baseURL")
        key = os.environ.get(provider.get("apiKeyEnv") or "") or (
            ((secrets.get("providers") or {}).get(name) or {}).get("apiKey"))
        url = split_url(str(base or ""))
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or not key:
            raise ValueError("模型地址或凭据未配置")
        if provider.get("api") == "openai-responses":
            content = [{"type": "input_text", "text": text}]
            if image is not None:
                content.append({"type": "input_image", "image_url": f"data:{mime};base64," + image})
            payload = {"model": model, "instructions": prompt, "store": False,
                       "max_output_tokens": tokens, "stream": False,
                       "input": [{"role": "user", "content": content}]}
            path = "/responses"
        else:
            content = text if image is None else [{"type": "text", "text": text},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + image}}]
            payload = {"model": model, "max_tokens": tokens, "stream": False,
                       "messages": [{"role": "system", "content": prompt},
                                    {"role": "user", "content": content}]}
            path = "/chat/completions"
        reply = JsonHttpClient(base=str(base).rstrip("/"), timeout=300, limit=2 * 1024 * 1024,
                               proxy=False, redirect=False).request_json("POST", path, payload, token=key)
        if path == "/responses":
            value = "".join(part.get("text", "") for item in reply.get("output", [])
                            if item.get("type") == "message" for part in item.get("content", [])
                            if part.get("type") == "output_text")
        else:
            value = reply["choices"][0]["message"]["content"]
        if not isinstance(value, str) or not value.strip():
            raise ValueError("模型返回空文本")
        return {"ok": True, "text": value, "provider": name, "model": model}

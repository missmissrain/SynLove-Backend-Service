"""功能：由 Models 服务独占管理对话模型目录与 provider 凭据。
实现：读取脱敏列表，校验默认模型、上下文窗口和新 provider，备份后原子保存并在第二文件失败时回滚。
注册参数：root 为后台仓库根；SYNLOVE_MODEL_CONFIG_DIR 可指定隔离配置目录，默认从生产根定位 models/config。
"""
import json
import hashlib
import os
import re
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

from kernel.storage.AtomicJson import AtomicJson
from kernel.transport.HttpJson import split_url
from kernel.registry.ProjectPaths import model_config_dir

class ModelConfigStore:
    """模型配置及 provider 凭据的单一写入入口。"""
    def __init__(self, root, env=None):
        """root 为后台仓库根；env 为 Models 私有环境；锁保护并发更新。"""
        self.root = Path(root)
        self.env = env if env is not None else {}
        self.lock = threading.RLock()
    def _paths(self):
        """无参数；返回模型定义与密钥文件路径，找不到生产根则显式失败。"""
        directory = model_config_dir(self.root)
        return directory / "modelConfig.json", directory / "secrets.json"
    def _read(self, path, optional=False):
        """path 为 JSON 文件；optional 允许缺失，返回对象且拒绝损坏配置。"""
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            if optional:
                return {}
            raise
        if not isinstance(value, dict):
            raise ValueError("模型配置必须是 JSON 对象")
        return value
    def _save(self, path, value):
        """path/value 为目标与内容；先保留原件，再原子替换。"""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        shutil.copyfile(path, path.with_name(path.name + ".bak-" + stamp))
        AtomicJson.write(path, value)
    def models(self):
        """无参数；返回控制台所需的脱敏模型目录。"""
        with self.lock:
            cfg = self._read(self._paths()[0])
            providers = []
            for name, item in (cfg.get("providers") or {}).items():
                providers.append({"id": name, "baseURL": item.get("baseURL"),
                                  "models": [{key: row.get(key) for key in
                                              ("id", "name", "input", "pricing", "contextWindow")}
                                             for row in item.get("models", [])]})
            return {"default": cfg.get("defaultModel") or {}, "providers": providers}

    def harness_bootstrap(self):
        """无参数；只返回模型元数据和代理相对路径，不下发上游地址或密钥。"""
        with self.lock:
            cfg = self._read(self._paths()[0])
            providers, retired, env_refs = {}, set(), set()
            for name, source in (cfg.get("providers") or {}).items():
                self._check_name(name)
                provider = {key: source[key] for key in (
                    "displayName", "api", "timeoutMs", "streamIdleTimeoutMs", "websocketConnectTimeoutMs",
                    "defaultContextWindow", "reasoning", "compat", "models") if key in source}
                provider["models"] = [{key: row[key] for key in (
                    "id", "name", "input", "contextWindow", "reasoningEfforts", "pricing") if key in row}
                    for row in source.get("models", [])]
                suffix = hashlib.sha256(name.encode("utf-8")).hexdigest().upper()
                provider.update({"baseURL": "/_model/" + name,
                                 "apiKeyEnv": "SYNLOVE_MODEL_PROXY_" + suffix,
                                 "baseURLEnv": "SYNLOVE_MODEL_PROXY_BASE_" + suffix})
                providers[name] = provider
                if source.get("apiKeyEnv"):
                    retired.add(source["apiKeyEnv"])
                if source.get("baseURLEnv"):
                    env_refs.add(source["baseURLEnv"])
            default = cfg.get("defaultModel") or {}
            if default.get("provider") not in providers or not any(
                    row.get("id") == default.get("model")
                    for row in providers[default["provider"]].get("models", [])):
                raise ValueError("默认模型未在 Models 目录登记")
            for field in ("httpApiKeyEnv", "accessTokenEnv", "appIdEnv"):
                if (cfg.get("tts") or {}).get(field):
                    retired.add(cfg["tts"][field])
            return {"modelProxyProtocol": 1, "providers": providers, "defaultModel": default,
                    "retiredCredentialRefs": sorted(retired),
                    "retiredEnvironmentRefs": sorted(env_refs | retired)}

    @staticmethod
    def _check_name(name):
        """name 为 provider 标识；禁止路径及保留段进入代理路由。"""
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("provider 标识无效")

    def provider(self, name):
        """name 为 provider 标识；从唯一目录即时解析地址、协议及所属服务密钥。"""
        self._check_name(name)
        with self.lock:
            path, secrets = self._paths()
            cfg = self._read(path)
            source = (cfg.get("providers") or {}).get(name)
            if not isinstance(source, dict):
                raise KeyError("模型 provider 未登记")
            item = dict(source)
            def value(field):
                """field 为环境变量引用字段；优先进程显式设置，其次服务私有环境。"""
                ref = str(item.get(field) or "")
                return os.environ.get(ref) or self.env.get(ref)
            base = value("baseURLEnv") or item.get("baseURL")
            url = split_url(str(base or ""))
            if (url.scheme not in ("http", "https") or not url.hostname or
                    url.username or url.password or url.query or url.fragment):
                raise ValueError("模型 provider 地址无效")
            key = value("apiKeyEnv") or ((self._read(secrets, optional=True).get("providers") or {})
                                        .get(name) or {}).get("apiKey")
            if item.get("apiKey"):
                raise ValueError("模型凭据必须迁入 secrets.json")
            item.update({"baseURL": str(base).rstrip("/"), "apiKey": key or ""})
            return item
    def failover(self):
        """无参数；返回经过模型目录校验的故障转移候选，不泄露 provider 凭据。"""
        with self.lock:
            cfg = self._read(self._paths()[0])
            settings = cfg.get("failover") or {}
            providers = cfg.get("providers") or {}
            default = cfg.get("defaultModel") or {}
            order = settings.get("order") or []
            candidates = []
            def add(row):
                """row 为候选 provider/model；只保留已登记模型并按首次出现去重。"""
                name, model = row.get("provider"), row.get("model")
                if not isinstance(name, str) or not isinstance(model, str):
                    return
                provider = providers.get(name) or {}
                if (name and model and any(item.get("id") == model for item in provider.get("models", []))
                        and {"provider": name, "model": model} not in candidates):
                    candidates.append({"provider": name, "model": model})
            if order:
                for row in order:
                    if isinstance(row, dict):
                        add(row)
            if not candidates:
                add(default)
                for name, provider in providers.items():
                    if name == "gemma-local":
                        continue
                    key = self.provider(name)["apiKey"]
                    if key:
                        for item in provider.get("models", []):
                            add({"provider": name, "model": item.get("id")})
            cooldown = settings.get("cooldownMs")
            if not isinstance(cooldown, (int, float)) or isinstance(cooldown, bool) or cooldown <= 0:
                cooldown = 3600000
            return {"enabled": settings.get("enabled") is not False,
                    "order": [f'{item["provider"]}/{item["model"]}' for item in candidates],
                    "candidates": candidates, "cooldownMs": cooldown,
                    "default": cfg.get("defaultModel")}
    def set_default(self, body):
        """body 含 provider/model；验证登记后设置默认模型并保留备份。"""
        name = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()
        with self.lock:
            path, _ = self._paths()
            cfg = self._read(path)
            item = (cfg.get("providers") or {}).get(name)
            if item is None:
                raise ValueError("没有 provider：" + name)
            if not any(row.get("id") == model for row in item.get("models", [])):
                raise ValueError("provider 下没有模型：" + model)
            cfg["defaultModel"] = {"provider": name, "model": model}
            cfg["updatedAt"] = datetime.now(timezone.utc).isoformat()
            self._save(path, cfg)
            return {"ok": True, "default": cfg["defaultModel"], "note": "已写入 modelConfig.json，重启后端服务后生效"}
    def set_context_window(self, body):
        """body 含 provider/model/tokens；验证 4000 到 4000000 的整数窗口后保存。"""
        name = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()
        raw = body.get("tokens")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not float(raw).is_integer():
            raise ValueError("上下文窗口需要整数")
        tokens = int(raw)
        if not 4000 <= tokens <= 4000000:
            raise ValueError("上下文窗口需要是 4000 ~ 4000000 之间的整数")
        with self.lock:
            path, _ = self._paths()
            cfg = self._read(path)
            rows = ((cfg.get("providers") or {}).get(name) or {}).get("models") or []
            item = next((row for row in rows if row.get("id") == model), None)
            if item is None:
                raise ValueError("provider 下没有模型：" + model)
            item["contextWindow"] = tokens
            cfg["updatedAt"] = datetime.now(timezone.utc).isoformat()
            self._save(path, cfg)
            return {"ok": True, "provider": name, "model": model, "contextWindow": tokens,
                    "note": f"已把 {model} 的上下文窗口设为 {tokens:,} tokens，重启后端服务后生效"}
    def add_model(self, body):
        """body 含 provider/model 等显式字段；新模型与可选 apiKey 分文件保存，失败回滚。"""
        name = str(body.get("provider") or "").strip()
        model = str(body.get("model") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) or not model:
            raise ValueError("provider 或模型 id 无效")
        base = str(body.get("baseURL") or "").strip().rstrip("/")
        key = str(body.get("apiKey") or "").strip()
        with self.lock:
            path, secret_path = self._paths()
            cfg = self._read(path)
            original = json.loads(json.dumps(cfg, ensure_ascii=False))
            providers = cfg.setdefault("providers", {})
            if name not in providers:
                url = split_url(base)
                if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                    raise ValueError("新建 provider 时 baseURL 必须是 HTTP 地址")
                providers[name] = {"displayName": str(body.get("displayName") or name).strip() or name,
                                   "api": str(body.get("api") or "openai-completions"),
                                   "baseURL": base,
                                   "apiKeyEnv": re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_API_KEY",
                                   "models": []}
            else:
                if base:
                    url = split_url(base)
                    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                        raise ValueError("baseURL 必须是 HTTP 地址")
                    providers[name]["baseURL"] = base
                providers[name].setdefault("models", [])
            rows = providers[name]["models"]
            if any(row.get("id") == model for row in rows):
                raise ValueError("模型已存在：" + model)
            rows.append({"id": model, "name": str(body.get("name") or "").strip() or model,
                         "input": ["text", "image"] if body.get("vision") is True else ["text"]})
            cfg["updatedAt"] = datetime.now(timezone.utc).isoformat()
            self._save(path, cfg)
            if key:
                try:
                    secrets = self._read(secret_path, optional=True)
                    secrets.setdefault("providers", {}).setdefault(name, {})["apiKey"] = key
                    AtomicJson.write(secret_path, secrets)
                except Exception:
                    AtomicJson.write(path, original)
                    raise
            note = "模型定义已写入 modelConfig.json" + ("，密钥单独写入 secrets.json" if key else "")
            return {"ok": True, "provider": name, "model": model,
                    "note": note + "（含备份），重启后端服务后生效"}

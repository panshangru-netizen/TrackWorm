"""Private provider settings and the small chat protocol shared by compatible services."""

import base64
import ctypes
from ctypes import wintypes
import ipaddress
import json
import os
from pathlib import Path
import socket
from tempfile import NamedTemporaryFile
from threading import RLock
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .jobs import RequestError


PROVIDERS = [
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-flash",
    },
    {
        "id": "qwen",
        "label": "通义千问 · 北京",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
    },
    {"id": "zhipu", "label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.4"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-5-mini"},
    {"id": "anthropic", "label": "Anthropic Claude", "base_url": "https://api.anthropic.com/v1",
     "model": "claude-haiku-5-5"},
    {
        "id": "ollama", "label": "本机 Ollama",
        "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:8b",
    },
    {
        "id": "gemini",
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-4-hydrogen",
    },
    {
        "id": "custom",
        "label": "自定义 / 本机兼容接口",
        "base_url": "http://127.0.0.1:1234/v1",
        "model": "local-model",
    },
]
_PROVIDERS = {p["id"]: p for p in PROVIDERS}


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def atomic_write(path, data):
    temp = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(data)
        temp.replace(path)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _write_json(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _crypt(data, protect):
    if os.name != "nt":
        raise ValueError("此平台支持在当前工作台会话中使用密钥。")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    raw = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(raw, ctypes.c_void_p))
    result = Blob()
    dll = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = dll.CryptProtectData if protect else dll.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ValueError("Windows 凭据加密存储不可用。")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(result.data)


def _loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        raise ValueError("请输入完整的 API 地址。")
    base = value.rstrip("/").removesuffix("/chat/completions").removesuffix("/messages").rstrip("/")
    parts = urlsplit(base)
    if (
        not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
        or parts.query
        or "\\" in base
        or not (parts.scheme == "https" or parts.scheme == "http" and _loopback(parts.hostname))
    ):
        raise ValueError("远程 API 地址需要 HTTPS，本机可使用 HTTP。")
    _ = parts.port
    return base


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Preferences:
    def __init__(self, path):
        self.path = path
        self.lock = RLock()

    def get(self):
        with self.lock:
            value = _load(self.path)
            return {"mode": value.get("mode"), "theme": value.get("theme", "system")}

    def set(self, body):
        with self.lock:
            data = {**self.get(), **body}
            if data["mode"] not in (None, "standard", "expert") or data["theme"] not in (
                "dark",
                "light",
                "system",
            ):
                raise ValueError("工作台模式或外观选项无效。")
            _write_json(self.path, data)
            return data


class Connection:
    def __init__(self, path):
        self.path = path
        self.lock = RLock()
        self.secret = ""
        self.revision = 0
        data = _load(path)
        preset = _PROVIDERS.get(data.get("provider"), PROVIDERS[0])
        self.profiles = {k: v for k, v in (data.get("profiles") or {}).items()
                         if k in _PROVIDERS and isinstance(v, dict)} if isinstance(data.get("profiles"), dict) else {}
        if preset["id"] not in self.profiles and data.get("provider") == preset["id"]:
            self.profiles[preset["id"]] = {k: data[k] for k in ("base_url", "model", "encrypted_key") if k in data}
        data = self.profiles.get(preset["id"], {})
        self.settings = {k: data.get(k, preset.get(k)) for k in ("base_url", "model")}
        self.settings["provider"] = preset["id"]
        self.envelope = data.get("encrypted_key", "")
        if self.envelope:
            try:
                self.secret = _crypt(base64.b64decode(self.envelope, validate=True), False).decode()
            except (ValueError, OSError):
                self.envelope = ""

    def get(self):
        with self.lock:
            return {
                **self.settings,
                "providers": [{**p, **{k: v for k, v in self.profiles.get(p["id"], {}).items()
                                     if k in ("model", "base_url")},
                               "remember": bool(self.profiles.get(p["id"], {}).get("encrypted_key"))}
                              for p in PROVIDERS],
                "has_key": bool(self.secret),
                "remember": bool(self.envelope),
                "can_remember": os.name == "nt",
            }

    def set(self, body):
        with self.lock:
            provider = body.get("provider", self.settings["provider"])
            if provider not in _PROVIDERS:
                raise ValueError("请选择 AI 服务商。")
            saved = self.profiles.get(provider, {})
            defaults = self.settings if provider == self.settings["provider"] else {**_PROVIDERS[provider], **saved}
            base = endpoint(body.get("base_url", defaults["base_url"]))
            model = body.get("model", defaults["model"])
            if (
                not isinstance(model, str)
                or not model.strip()
                or len(model) > 240
                or any(ord(c) < 32 for c in model)
            ):
                raise ValueError("请填写此服务可用的模型名称。")
            same = (provider, base) == (self.settings["provider"], self.settings["base_url"])
            env = self.envelope if same else saved.get("encrypted_key", "") if saved.get("base_url") == base else ""
            secret = self.secret if same else ""
            if env and not same and "api_key" not in body:
                try:
                    secret = _crypt(base64.b64decode(env, validate=True), False).decode()
                except (ValueError, OSError):
                    env = ""
            secret = body.get("api_key", secret)
            remember = body.get("remember", bool(env))
            if (
                type(remember) is not bool
                or not isinstance(secret, str)
                or len(secret) > 8192
                or any(ord(c) < 32 for c in secret)
            ):
                raise ValueError("密钥或保存选项无效。")
            secret = secret.strip()
            env = base64.b64encode(_crypt(secret.encode(), True)).decode() if remember and secret else ""
            settings = {"provider": provider, "base_url": base, "model": model.strip()}
            profiles = {**self.profiles, provider: {"base_url": base, "model": model.strip(), "encrypted_key": env}}
            _write_json(self.path, {**settings, "encrypted_key": env, "profiles": profiles})
            self.profiles = profiles
            self.settings, self.secret, self.envelope = settings, secret, env
            self.revision += 1
            return self.get()

    def snapshot(self):
        with self.lock:
            base = endpoint(self.settings["base_url"])
            if not self.secret and not _loopback(urlsplit(base).hostname):
                raise ValueError("请在 AI 设置中填写此服务的 API Key。")
            return base, self.settings["model"], self.secret, self.revision

    def _request(self, snapshot, messages=None):
        base, model, secret, revision = snapshot
        with self.lock:
            if self.revision != revision:
                raise ValueError("连接设置已变更，请重新生成方案。")
            anthropic = self.settings["provider"] == "anthropic"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "TrackWorm",
        }
        if anthropic:
            headers.update({"x-api-key": secret, "anthropic-version": "2023-06-01"})
        elif secret:
            headers["Authorization"] = "Bearer " + secret
        payload = None
        path = "/models"
        if messages is not None:
            path = "/messages" if anthropic else "/chat/completions"
            payload = {"model": model, "stream": False, "messages": messages}
            if anthropic:
                payload["max_tokens"] = 8192
                payload["messages"] = [entry for entry in messages if entry["role"] != "system"]
                system = [entry["content"] for entry in messages if entry["role"] == "system"]
                if system:
                    payload["system"] = "\n\n".join(system)
        req = Request(base + path, json.dumps(payload, ensure_ascii=False).encode() if payload else None, headers)
        opener = (build_opener(ProxyHandler({}), _Direct()) if _loopback(urlsplit(base).hostname)
                  else build_opener(_Direct()))
        try:
            with opener.open(req, timeout=75) as response:
                data = response.read(1024 * 1024 + 1)
        except HTTPError as exc:
            exc.close()
            reason = {400: "请核对模型名称和接口协议。", 401: "密钥无效，请重新填写该服务的 API Key。",
                      402: "服务账户额度不足。", 403: "密钥缺少权限，请核对所选模型、工作区与地区。",
                      404: "未找到接口或模型，请核对基础地址、模型和本机已加载的模型。",
                      429: "请求达到频率或额度限制，请检查账户额度或稍后重试。"}.get(exc.code, "请稍后重试或检查服务状态。")
            raise RequestError(502, f"AI 服务返回 HTTP {exc.code}。{reason}") from None
        except (URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise RequestError(502, "未能连接 AI 服务，请检查地址和网络连接。") from exc
        if len(data) > 1024 * 1024:
            raise RequestError(502, "AI 回复超过大小限制。")
        try:
            return json.loads(data), anthropic
        except (ValueError, RecursionError):
            raise RequestError(502, "服务没有返回 JSON，请核对 API 地址和接口协议。") from None

    def models(self):
        data, _ = self._request(self.snapshot())
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise RequestError(502, "这个服务没有返回模型列表，可直接填写模型名称。")
        return [item["id"] for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)][:300]

    def chat(self, snapshot, messages):
        data, anthropic = self._request(snapshot, messages)
        try:
            if anthropic:
                value = "\n".join(block["text"] for block in data["content"] if block["type"] == "text")
            else:
                value = data["choices"][0]["message"]["content"]
            if not isinstance(value, str) or not value.strip():
                raise ValueError
            return value
        except (KeyError, IndexError, ValueError, TypeError):
            raise RequestError(502, "AI 服务未返回兼容的消息正文，请检查模型设置。") from None

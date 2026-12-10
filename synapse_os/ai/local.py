"""Local, free intelligence: Ollama and any OpenAI-compatible server (llama.cpp, LM Studio, vLLM ...)."""

from __future__ import annotations

import ipaddress
import json
import time
from urllib.parse import urlparse

import httpx

from ..config import OllamaConfig, OpenAICompatConfig
from .base import AIRequest, AIResult, OnText, Provider, ProviderError, ProviderUnavailable, ThinkFilter, strip_think


def is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False


class OllamaProvider(Provider):
    name = "ollama"
    label = "Local model (Ollama)"
    local = True
    external = False

    def __init__(self, cfg: OllamaConfig):
        self.cfg = cfg
        self._tags: tuple[float, list[str] | None] = (0.0, None)

    @property
    def base(self) -> str:
        return self.cfg.base_url.rstrip("/")

    def enabled(self) -> bool:
        return bool(self.cfg.enabled)

    def installed_models(self, max_age: float = 20.0) -> list[str] | None:
        stamp, models = self._tags
        if time.monotonic() - stamp < max_age:
            return models
        try:
            with httpx.Client(timeout=2.5, trust_env=False) as client:
                data = client.get(f"{self.base}/api/tags").json()
            models = [m.get("name") or m.get("model") for m in data.get("models", [])]
        except Exception:  # noqa: BLE001 - not running
            models = None
        self._tags = (time.monotonic(), models)
        return models

    @staticmethod
    def _has(models: list[str], wanted: str) -> bool:
        if wanted in models:
            return True
        if ":" not in wanted:
            return f"{wanted}:latest" in models
        return False

    def available(self) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "disabled in settings"
        if not self.cfg.chat_model:
            return False, "no chat model configured (run `synapse doctor` for a recommendation)"
        models = self.installed_models()
        if models is None:
            return False, f"Ollama is not running at {self.base}"
        if not self._has(models, self.cfg.chat_model):
            return False, f"model '{self.cfg.chat_model}' is not installed (ollama pull {self.cfg.chat_model})"
        return True, f"ready ({self.cfg.chat_model})"

    def model_for(self, req: AIRequest) -> str:
        if req.tier == "light" and self.cfg.light_model:
            models = self.installed_models() or []
            if self._has(models, self.cfg.light_model):
                return self.cfg.light_model
        return self.cfg.chat_model

    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        model = self.model_for(req)
        messages = ([{"role": "system", "content": req.system}] if req.system else []) + \
                   [{"role": m.role, "content": m.content} for m in req.messages]
        options: dict = {"num_ctx": self.cfg.num_ctx, "num_predict": max(512, req.max_tokens * 3)}
        if req.temperature is not None:
            options["temperature"] = req.temperature
        body: dict = {"model": model, "messages": messages, "stream": True, "options": options, "keep_alive": "15m"}
        if req.json_mode:
            body["format"] = req.json_schema or "json"
        started = time.perf_counter()
        filt = ThinkFilter()
        parts: list[str] = []
        final: dict = {}
        try:
            with httpx.Client(timeout=httpx.Timeout(self.cfg.timeout_seconds, connect=5.0), trust_env=False) as client:
                with client.stream("POST", f"{self.base}/api/chat", json=body) as resp:
                    if resp.status_code == 404:
                        raise ProviderUnavailable(f"Ollama model '{model}' not found")
                    if resp.status_code >= 400:
                        raise ProviderError(f"Ollama error {resp.status_code}: {resp.read()[:300]!r}")
                    for line in resp.iter_lines():
                        if not line:
                            continue
                        event = json.loads(line)
                        if event.get("error"):
                            raise ProviderError(f"Ollama: {event['error']}")
                        delta = (event.get("message") or {}).get("content") or ""
                        visible = filt.feed(delta)
                        if visible:
                            parts.append(visible)
                            if on_text and not req.json_mode:
                                on_text(visible)
                        if event.get("done"):
                            final = event
        except httpx.ConnectError as exc:
            self._tags = (0.0, None)
            raise ProviderUnavailable(f"Ollama is not reachable at {self.base}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama request failed: {exc}") from exc
        tail = filt.flush()
        if tail:
            parts.append(tail)
            if on_text and not req.json_mode:
                on_text(tail)
        text = strip_think("".join(parts))
        return AIResult(text=text, provider=self.name, provider_label=f"Local model ({model} via Ollama)", model=model,
                        input_tokens=final.get("prompt_eval_count"), output_tokens=final.get("eval_count"),
                        duration_ms=int((time.perf_counter() - started) * 1000), stop_reason=final.get("done_reason"))


class OpenAICompatProvider(Provider):
    name = "openai_compat"

    def __init__(self, cfg: OpenAICompatConfig, secret_lookup=None):
        self.cfg = cfg
        self._secret = secret_lookup or (lambda name: None)
        self.local = is_local_url(cfg.base_url)
        self.external = not self.local
        self.label = "Local model (OpenAI-compatible server)" if self.local else "Remote OpenAI-compatible server"

    def enabled(self) -> bool:
        return bool(self.cfg.enabled)

    def is_metered(self) -> bool:
        # A remote endpoint may bill per token. Only the user can declare a remote server free.
        return self.external and not self.cfg.remote_is_free

    def _headers(self) -> dict:
        key = self._secret(self.cfg.api_key_secret) if self.cfg.api_key_secret else None
        return {"Authorization": f"Bearer {key}"} if key else {}

    def available(self) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "disabled in settings"
        if not self.cfg.model:
            return False, "no model configured"
        try:
            with httpx.Client(timeout=3.0, trust_env=not self.local) as client:
                resp = client.get(f"{self.cfg.base_url.rstrip('/')}/models", headers=self._headers())
            if resp.status_code >= 500:
                return False, f"server error {resp.status_code}"
        except Exception:  # noqa: BLE001
            return False, f"server not reachable at {self.cfg.base_url}"
        return True, f"ready ({self.cfg.model})"

    def model_for(self, req: AIRequest) -> str:  # noqa: ARG002
        return self.cfg.model

    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        messages = ([{"role": "system", "content": req.system}] if req.system else []) + \
                   [{"role": m.role, "content": m.content} for m in req.messages]
        body: dict = {"model": self.cfg.model, "messages": messages, "max_tokens": req.max_tokens, "stream": True}
        if req.temperature is not None:
            body["temperature"] = req.temperature
        if req.json_mode:
            body["response_format"] = {"type": "json_object"}
        started = time.perf_counter()
        filt = ThinkFilter()
        parts: list[str] = []
        usage: dict = {}
        url = f"{self.cfg.base_url.rstrip('/')}/chat/completions"
        try:
            with httpx.Client(timeout=httpx.Timeout(self.cfg.timeout_seconds, connect=5.0), trust_env=not self.local) as client:
                with client.stream("POST", url, json=body, headers=self._headers()) as resp:
                    if resp.status_code >= 400:
                        raise ProviderError(f"server error {resp.status_code}: {resp.read()[:300]!r}")
                    for line in resp.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        event = json.loads(payload)
                        usage = event.get("usage") or usage
                        for choice in event.get("choices", []):
                            delta = (choice.get("delta") or {}).get("content") or ""
                            visible = filt.feed(delta)
                            if visible:
                                parts.append(visible)
                                if on_text and not req.json_mode:
                                    on_text(visible)
        except httpx.ConnectError as exc:
            raise ProviderUnavailable(f"server not reachable at {self.cfg.base_url}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"request failed: {exc}") from exc
        tail = filt.flush()
        if tail:
            parts.append(tail)
        return AIResult(text=strip_think("".join(parts)), provider=self.name,
                        provider_label=f"{self.label} ({self.cfg.model})", model=self.cfg.model,
                        input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                        external=self.external, duration_ms=int((time.perf_counter() - started) * 1000))

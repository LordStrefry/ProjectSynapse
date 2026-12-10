"""The intelligence router: picks a provider for each task, asks SENTINEL, falls back, reports.

Order of preference comes from ``providers.routing`` (per task tier) with the user's explicit choice
first. Each attempt (blocked by policy, unavailable, failed, used) is recorded in the result so the UI
can show exactly which provider handled a task and why others were skipped. The extractive provider is
always the last resort, so SYNAPSE keeps working with no model at all.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
import time
from typing import Callable

from ..config import SynapseConfig
from ..sentinel import Sentinel
from .base import (AIRequest, AIResult, NoProviderAvailable, OnText, Provider, ProviderError, ProviderUnavailable,
                   extract_json)
from .claude import AnthropicAPIProvider, ClaudeCodeProvider
from .extractive import ExtractiveProvider
from .local import OllamaProvider, OpenAICompatProvider

log = logging.getLogger(__name__)


class ModelBudget:
    """Limits on model use while a NOCTURNE task runs: a number of calls, and optionally local models only."""

    def __init__(self, limit: int | None, *, local_only: bool = True, used: int = 0):
        self.limit = limit
        self.local_only = local_only
        self.used = used
        self._lock = threading.Lock()

    def refusal(self, provider: Provider) -> str | None:
        if provider.name == "extractive":
            return None
        if self.local_only and provider.external:
            return "background research uses local models only (Settings: research queue)"
        with self._lock:
            if self.limit is not None and self.used >= self.limit:
                return f"this research task has used all {self.limit} of its model calls"
        return None

    def spend(self) -> None:
        with self._lock:
            self.used += 1


MODEL_BUDGET: contextvars.ContextVar[ModelBudget | None] = contextvars.ContextVar("synapse_model_budget", default=None)


@contextlib.contextmanager
def model_budget(budget: ModelBudget | None):
    token = MODEL_BUDGET.set(budget)
    try:
        yield budget
    finally:
        MODEL_BUDGET.reset(token)


class AIRouter:
    def __init__(self, config: SynapseConfig, sentinel: Sentinel, secret_lookup: Callable[[str], str | None]):
        self.config = config
        self.sentinel = sentinel
        self._secret = secret_lookup
        self.providers: dict[str, Provider] = {}
        self.reload(config)

    def reload(self, config: SynapseConfig) -> None:
        self.config = config
        pc = config.providers
        self.providers = {
            "ollama": OllamaProvider(pc.ollama),
            "openai_compat": OpenAICompatProvider(pc.openai_compat, self._secret),
            "claude_code": ClaudeCodeProvider(pc.claude_code),
            "anthropic_api": AnthropicAPIProvider(pc.anthropic_api, self._secret),
            "extractive": ExtractiveProvider(),
        }

    def candidates(self, req: AIRequest) -> list[str]:
        routing = self.config.providers.routing
        order = list(getattr(routing, req.tier, routing.standard))
        if req.preferred and req.preferred in self.providers:
            order = [req.preferred] + [p for p in order if p != req.preferred]
        order = [p for p in dict.fromkeys(order) if p in self.providers and p != "extractive"]
        return order + ["extractive"]

    def plan(self, req: AIRequest) -> list[dict]:
        """Dry run: which providers would be considered for this request, and why each would be skipped."""
        out = []
        for name in self.candidates(req):
            provider = self.providers[name]
            decision = self.sentinel.authorize_ai(provider, req)
            ok, why = provider.available() if decision.allowed else (False, "")
            out.append({"provider": name, "label": provider.label, "policy": decision.reason, "allowed": decision.allowed,
                        "available": ok, "detail": why})
        return out

    def complete(self, req: AIRequest, on_text: OnText | None = None,
                 on_reset: Callable[[], None] | None = None) -> AIResult:
        attempts: list[dict] = []
        budget = MODEL_BUDGET.get()
        for name in self.candidates(req):
            provider = self.providers[name]
            decision = self.sentinel.authorize_ai(provider, req)
            if not decision.allowed:
                if decision.code != "disabled":
                    attempts.append({"provider": name, "status": "blocked", "reason": decision.reason})
                continue
            refusal = budget.refusal(provider) if budget is not None else None
            if refusal:
                attempts.append({"provider": name, "status": "blocked", "reason": refusal})
                continue
            ok, why = provider.available()
            if not ok:
                attempts.append({"provider": name, "status": "unavailable", "reason": why})
                continue
            emitted = {"any": False}

            def relay(text: str) -> None:
                emitted["any"] = True
                if on_text:
                    on_text(text)

            started = time.perf_counter()
            if budget is not None and name != "extractive":
                budget.spend()
            try:
                result = provider.complete(req, relay if on_text else None)
            except ProviderUnavailable as exc:
                attempts.append({"provider": name, "status": "unavailable", "reason": str(exc)})
                if emitted["any"] and on_reset:
                    on_reset()
                continue
            except ProviderError as exc:
                attempts.append({"provider": name, "status": "failed", "reason": str(exc)})
                self.sentinel.record_usage(provider=name, model=provider.model_for(req), task=req.task, ok=False,
                                           error=str(exc), duration_ms=int((time.perf_counter() - started) * 1000))
                if emitted["any"] and on_reset:
                    on_reset()
                continue
            if req.json_mode:
                result.data = extract_json(result.text)
                if result.data is None:
                    attempts.append({"provider": name, "status": "failed", "reason": "reply was not valid JSON"})
                    self.sentinel.record_usage(provider=name, model=result.model, task=req.task, ok=False, result=result,
                                               error="invalid JSON")
                    continue
            result.external = provider.external
            attempts.append({"provider": name, "status": "used", "reason": why})
            result.attempts = attempts
            if name != "extractive":
                self.sentinel.record_usage(provider=name, model=result.model, task=req.task, ok=True, result=result)
            if provider.external:
                self.sentinel.log_transmission(
                    channel="ai", destination=result.provider_label, purpose=req.purpose or req.task,
                    summary=(req.messages[-1].content if req.messages else "")[:200], bytes_out=req.outbound_chars())
            return result
        raise NoProviderAvailable(attempts)

    def status(self) -> list[dict]:
        out = []
        probe = AIRequest.simple("status", "")
        for name, provider in self.providers.items():
            info = provider.describe()
            decision = self.sentinel.authorize_ai(provider, probe)
            info["policy_allows"] = decision.allowed or decision.code == "disabled"
            info["policy"] = decision.reason if not decision.allowed else "allowed"
            out.append(info)
        return out

    def best_label(self, tier: str = "standard") -> str:
        for item in self.plan(AIRequest.simple("probe", "", tier=tier)):
            if item["allowed"] and item["available"]:
                return item["label"]
        return self.providers["extractive"].label

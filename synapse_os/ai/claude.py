"""Claude providers.

``ClaudeCodeProvider`` - Claude through the official Claude Code CLI (``claude -p``) under the user's
own login. Anthropic documents that ``claude -p`` usage draws from the signed-in plan's usage limits.
SYNAPSE only treats it as cost-free after verifying that the CLI is signed in with a Claude
subscription (not an API/Console account, which is billed per token), removes API-key variables from
the child environment, disables every Claude Code tool, loads no user settings or MCP servers, and keeps
its own daily call and monthly equivalent-cost caps. It never reads Claude credentials itself.

``AnthropicAPIProvider`` - the metered Claude API through the official ``anthropic`` SDK. Disabled by
default and blocked by SENTINEL while zero-cost mode is on.

The primary zero-cost route remains the reverse direction: Claude Desktop / Claude Code calling SYNAPSE
as an MCP server (see ``synapse_os/mcp_server.py``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..config import AnthropicAPIConfig, ClaudeCodeConfig
from .base import AIRequest, AIResult, OnText, Provider, ProviderError, ProviderRefusal, ProviderUnavailable

# Environment variables that would make the Claude Code CLI bill an API account or a cloud provider.
STRIP_ENV = (
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "AWS_BEARER_TOKEN_BEDROCK",
    "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_VERTEX_PROJECT_ID",
)
_SUBSCRIPTION_RE = re.compile(r"\b(Claude\s+)?(Pro|Max|Teams?|Enterprise|Ultra)\b|subscription|claude\.ai", re.I)
_METERED_RE = re.compile(r"\bAPI\b|Console|API key|Bedrock|Vertex|Foundry", re.I)

# USD per million tokens (input, output). Used for budgets and "equivalent cost" display only.
# Verify current prices on Anthropic's pricing page; unknown models are costed at the highest rate.
PRICES = {
    "claude-fable-5-2": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    rates = PRICES.get(model) or max(PRICES.values())
    if model == "claude-haiku-5-5" and input_tokens > 100_000:
        rates = (0.50, 2.50)
    return round(input_tokens / 1e6 * rates[0] + output_tokens / 1e6 * rates[1], 6)


def classify_login(text: str) -> str:
    """Map ``claude auth status --text`` output to "subscription", "metered" or "unknown"."""
    method = ""
    for line in (text or "").splitlines():
        if line.lower().startswith("login method"):
            method = line.split(":", 1)[-1].strip()
            break
    if not method:
        return "unknown"
    if _SUBSCRIPTION_RE.search(method) and not re.search(r"\bAPI\b", method):
        return "subscription"
    if _METERED_RE.search(method):
        return "metered"
    return "unknown"


def render_transcript(req: AIRequest) -> str:
    if len(req.messages) == 1:
        return req.messages[0].content
    lines = []
    for m in req.messages[:-1]:
        lines.append(f"{'User' if m.role == 'user' else 'Assistant'}: {m.content}")
    return ("Conversation so far:\n\n" + "\n\n".join(lines) + "\n\nReply to the user's latest message:\n\n"
            + req.messages[-1].content)


class ClaudeCodeProvider(Provider):
    name = "claude_code"
    label = "Claude (via Claude Code, your Claude plan)"
    local = False
    external = True

    def __init__(self, cfg: ClaudeCodeConfig, runner=subprocess.run):
        self.cfg = cfg
        self._run = runner
        self._login: tuple[float, dict] | None = None

    def enabled(self) -> bool:
        return bool(self.cfg.enabled)

    def _exe(self) -> str | None:
        return shutil.which(self.cfg.command)

    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in STRIP_ENV}
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        return env

    def login_status(self, max_age: float = 600.0) -> dict:
        if self._login and time.monotonic() - self._login[0] < max_age:
            return self._login[1]
        exe = self._exe()
        status = {"installed": bool(exe), "logged_in": False, "method": None, "plan": "unknown"}
        if exe:
            try:
                out = self._run([exe, "auth", "status", "--text"], capture_output=True, text=True, timeout=20,
                                env=self._env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                text = (out.stdout or "") + (out.stderr or "")
                for line in text.splitlines():
                    if line.lower().startswith("login method"):
                        status["method"] = line.split(":", 1)[-1].strip()
                status["logged_in"] = out.returncode == 0 and bool(status["method"])
                status["plan"] = classify_login(text) if status["logged_in"] else "unknown"
            except (OSError, subprocess.SubprocessError) as exc:
                status["error"] = str(exc)
        self._login = (time.monotonic(), status)
        return status

    def is_metered(self) -> bool:
        if not self.cfg.enabled:
            return False
        plan = self.login_status()["plan"]
        if plan == "subscription":
            return False
        if plan == "unknown" and self.cfg.trust_unrecognised_login:
            return False
        return True

    def available(self) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "disabled in settings"
        st = self.login_status()
        if not st["installed"]:
            return False, f"Claude Code CLI '{self.cfg.command}' not found"
        if not st["logged_in"]:
            return False, "Claude Code is not signed in (run `claude`, then /login with your Claude account)"
        return True, f"signed in ({st['method']}; plan type: {st['plan']})"

    def model_for(self, req: AIRequest) -> str | None:  # noqa: ARG002
        return self.cfg.model or None

    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        exe = self._exe()
        if not exe:
            raise ProviderUnavailable("Claude Code CLI not found")
        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="synapse-claude-") as tmp:
            sys_file = Path(tmp) / "system.txt"
            sys_file.write_text(req.system or "You are a careful research assistant.", encoding="utf-8")
            args = [exe, "-p", "--output-format", "json", "--tools", "", "--no-session-persistence",
                    "--strict-mcp-config", "--setting-sources", "project", "--system-prompt-file", str(sys_file)]
            model = self.model_for(req)
            if model:
                args += ["--model", model]
            try:
                proc = self._run(args, input=render_transcript(req), capture_output=True, text=True, encoding="utf-8",
                                 timeout=self.cfg.timeout_seconds, env=self._env(), cwd=tmp,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise ProviderError("Claude Code timed out") from exc
            except OSError as exc:
                raise ProviderUnavailable(f"could not start Claude Code: {exc}") from exc
        data = None
        for line in reversed((proc.stdout or "").strip().splitlines()):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        if not isinstance(data, dict):
            detail = (proc.stderr or proc.stdout or "").strip()[:300]
            raise ProviderError(f"unexpected Claude Code output (exit {proc.returncode}): {detail}")
        if data.get("is_error") or data.get("subtype") not in (None, "success"):
            message = str(data.get("result") or data.get("subtype") or "error")[:300]
            if re.search(r"usage limit|rate limit|limit reached", message, re.I):
                raise ProviderUnavailable(f"Claude plan limit reached: {message}")
            raise ProviderError(f"Claude Code reported an error: {message}")
        text = str(data.get("result") or "")
        usage = data.get("usage") or {}
        model_usage = data.get("modelUsage") or {}
        used_model = next(iter(model_usage), None) or model
        if on_text:
            on_text(text)
        return AIResult(text=text, provider=self.name, provider_label=f"Claude ({used_model or 'default model'}) via Claude Code",
                        model=used_model, input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                        cost_usd=0.0, equiv_cost_usd=float(data.get("total_cost_usd") or 0.0), billable=False,
                        external=True, duration_ms=int((time.perf_counter() - started) * 1000),
                        stop_reason=data.get("stop_reason"))


class AnthropicAPIProvider(Provider):
    name = "anthropic_api"
    label = "Claude API (metered, billed per token)"
    local = False
    external = True

    def __init__(self, cfg: AnthropicAPIConfig, secret_lookup=None):
        self.cfg = cfg
        self._secret = secret_lookup or (lambda name: None)

    def enabled(self) -> bool:
        return bool(self.cfg.enabled)

    def is_metered(self) -> bool:
        return True

    def available(self) -> tuple[bool, str]:
        if not self.cfg.enabled:
            return False, "disabled in settings"
        try:
            import anthropic  # noqa: F401
        except ImportError:
            return False, "the 'anthropic' package is not installed (pip install synapse-os[claude-api])"
        if not self._secret(self.cfg.api_key_secret):
            return False, f"no API key stored (synapse secret set {self.cfg.api_key_secret})"
        return True, f"ready ({self.cfg.model})"

    def model_for(self, req: AIRequest) -> str:  # noqa: ARG002
        return self.cfg.model

    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderUnavailable("anthropic package not installed") from exc
        key = self._secret(self.cfg.api_key_secret)
        if not key:
            raise ProviderUnavailable("no API key stored")
        client = anthropic.Anthropic(api_key=key, max_retries=2)
        kwargs: dict = {
            "model": self.cfg.model,
            "max_tokens": max(req.max_tokens, 1024),
            "messages": [{"role": m.role, "content": m.content} for m in req.messages],
            "output_config": {"effort": self.cfg.effort},
        }
        if req.system:
            kwargs["system"] = req.system
        started = time.perf_counter()
        try:
            with client.messages.stream(**kwargs) as stream:
                for text in stream.text_stream:
                    if on_text and not req.json_mode:
                        on_text(text)
                final = stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise ProviderUnavailable("the stored Anthropic API key was rejected") from exc
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.APITimeoutError) as exc:
            raise ProviderUnavailable(f"Claude API temporarily unavailable: {type(exc).__name__}") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Claude API error {exc.status_code}") from exc
        if final.stop_reason == "refusal":
            raise ProviderRefusal("Claude declined this request")
        text = "".join(block.text for block in final.content if getattr(block, "type", "") == "text")
        cost = estimate_cost(final.model, final.usage.input_tokens, final.usage.output_tokens)
        return AIResult(text=text, provider=self.name, provider_label=f"Claude API ({final.model}, metered)",
                        model=final.model, input_tokens=final.usage.input_tokens, output_tokens=final.usage.output_tokens,
                        cost_usd=cost, equiv_cost_usd=cost, billable=True, external=True,
                        duration_ms=int((time.perf_counter() - started) * 1000), stop_reason=final.stop_reason)

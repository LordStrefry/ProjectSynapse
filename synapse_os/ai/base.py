"""Provider-neutral request/result types for SYNAPSE's intelligence layer."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

OnText = Callable[[str], None]


@dataclass
class ChatMessage:
    role: str  # "user" | "assistant"
    content: str


@dataclass
class AIRequest:
    task: str
    messages: list[ChatMessage]
    system: str = ""
    tier: str = "standard"            # light | standard | advanced
    max_tokens: int = 1500
    json_mode: bool = False
    json_schema: dict | None = None
    privacy: str = "personal"         # most sensitive privacy class of anything in the request
    sensitive_ok: bool = False        # user explicitly authorised sending flagged identifiers
    approved_external: bool = False   # user approved sending this "private" request to an external provider
    preferred: str | None = None      # provider the user picked for this request
    allow_external: bool = True       # False: local processing only (private conversations, restricted data)
    purpose: str = ""
    temperature: float | None = None
    context: dict = field(default_factory=dict)  # structured data for non-LLM fallbacks

    @classmethod
    def simple(cls, task: str, prompt: str, system: str = "", **kw) -> "AIRequest":
        return cls(task=task, messages=[ChatMessage("user", prompt)], system=system, **kw)

    def scan_text(self) -> str:
        return "\n".join([self.system] + [m.content for m in self.messages])

    def outbound_chars(self) -> int:
        return len(self.scan_text())


@dataclass
class AIResult:
    text: str
    provider: str
    provider_label: str
    model: str | None = None
    data: Any = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float = 0.0          # charged by a metered provider
    equiv_cost_usd: float = 0.0    # informational API-price equivalent (e.g. reported by Claude Code)
    billable: bool = False
    external: bool = False
    duration_ms: int = 0
    stop_reason: str | None = None
    attempts: list[dict] = field(default_factory=list)

    def attribution(self) -> dict:
        out = asdict(self)
        out.pop("text", None)
        out.pop("data", None)
        return out


class ProviderError(Exception):
    """A provider failed while handling a request."""


class ProviderUnavailable(ProviderError):
    """The provider cannot serve this request (not running, model missing, task unsupported...)."""


class ProviderRefusal(ProviderError):
    """The model declined the request."""


class NoProviderAvailable(ProviderError):
    def __init__(self, attempts: list[dict]):
        self.attempts = attempts
        reasons = "; ".join(f"{a['provider']}: {a['reason']}" for a in attempts)
        super().__init__(f"No intelligence provider could handle this request ({reasons})")


class Provider(ABC):
    name: str = ""
    label: str = ""
    local: bool = True       # runs on this computer
    external: bool = False   # request content leaves this computer

    def enabled(self) -> bool:
        return True

    def is_metered(self) -> bool:
        """True if a call may cause a per-use charge."""
        return False

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        ...

    def model_for(self, req: AIRequest) -> str | None:  # noqa: ARG002
        return None

    @abstractmethod
    def complete(self, req: AIRequest, on_text: OnText | None = None) -> AIResult:
        ...

    def describe(self) -> dict:
        ok, why = self.available() if self.enabled() else (False, "disabled in settings")
        return {"name": self.name, "label": self.label, "enabled": self.enabled(), "available": ok, "detail": why,
                "local": self.local, "external": self.external, "metered": self.is_metered()}


# ---------------------------------------------------------------------------------------------- JSON
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def extract_json(text: str) -> Any:
    """Parse the first JSON object/array in a model reply (tolerates code fences and chatter)."""
    if not text:
        return None
    candidates = [m.group(1) for m in _FENCE.finditer(text)] + [text]
    for candidate in candidates:
        candidate = candidate.strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass
        for opener, closer in (("{", "}"), ("[", "]")):
            start = candidate.find(opener)
            while start != -1:
                depth, in_str, esc = 0, False, False
                for i in range(start, len(candidate)):
                    ch = candidate[i]
                    if in_str:
                        if esc:
                            esc = False
                        elif ch == "\\":
                            esc = True
                        elif ch == '"':
                            in_str = False
                        continue
                    if ch == '"':
                        in_str = True
                    elif ch == opener:
                        depth += 1
                    elif ch == closer:
                        depth -= 1
                        if depth == 0:
                            try:
                                return json.loads(candidate[start:i + 1])
                            except json.JSONDecodeError:
                                break
                start = candidate.find(opener, start + 1)
    return None


class ThinkFilter:
    """Remove ``<think>...</think>`` reasoning blocks some local models print inline (also when streaming)."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.inside = False
        self.buffer = ""

    def feed(self, chunk: str) -> str:
        self.buffer += chunk
        out = []
        while self.buffer:
            if self.inside:
                end = self.buffer.find(self.CLOSE)
                if end == -1:
                    keep = len(self.CLOSE) - 1
                    self.buffer = self.buffer[-keep:] if len(self.buffer) > keep else self.buffer
                    return "".join(out)
                self.buffer = self.buffer[end + len(self.CLOSE):]
                self.inside = False
            else:
                start = self.buffer.find(self.OPEN)
                if start == -1:
                    # hold back a possible partial "<think" at the end
                    tail = 0
                    for k in range(1, len(self.OPEN)):
                        if self.buffer.endswith(self.OPEN[:k]):
                            tail = k
                    out.append(self.buffer[: len(self.buffer) - tail])
                    self.buffer = self.buffer[len(self.buffer) - tail:]
                    return "".join(out)
                out.append(self.buffer[:start])
                self.buffer = self.buffer[start + len(self.OPEN):]
                self.inside = True
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self.inside else self.buffer
        self.buffer = ""
        return rest


def strip_think(text: str) -> str:
    return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()

"""Changing settings safely (shared by the web interface and the CLI).

Changes that could cost money, widen what leaves the computer, or expose the server are applied only
after an explicit confirmation of exactly that change set. These rules are deterministic code, not
model instructions.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
from typing import Any

from .config import PRIVACY_ORDER, SynapseConfig

# Settings the interface may change. Everything else (paths, internal tuning) is CLI/config-file only.
EDITABLE_PREFIXES = (
    "cost.", "privacy.", "providers.", "embeddings.", "research.", "voice.", "backup.", "learning.", "ui.",
    "nocturne.", "cortex.",
    "server.allowed_hosts", "server.public_base_url", "server.session_days", "server.open_browser",
    "vault.watch", "vault.trash_days", "vault.history_days", "vault.history_versions", "vault.assign_ids",
)
SECRET_LIKE = ("api_key", "token", "password")


def get_dotted(data: dict, key: str) -> Any:
    node: Any = data
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    return node


def set_dotted(data: dict, key: str, value: Any) -> None:
    parts = key.split(".")
    node = data
    for part in parts[:-1]:
        if part not in node or not isinstance(node[part], dict):
            raise KeyError(key)
        node = node[part]
    if parts[-1] not in node:
        raise KeyError(key)
    node[parts[-1]] = value


def _is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def review_change(key: str, old: Any, new: Any) -> str | None:
    """Return a warning when a change needs explicit confirmation, else None."""
    if key == "cost.zero_cost_mode" and new is False:
        return ("Turning zero-cost mode off lets metered providers you have separately enabled (for example the "
                "Anthropic API) incur charges, up to your monthly budget.")
    if key == "cost.metered_monthly_budget_usd" and float(new or 0) > float(old or 0):
        return f"Raises the monthly budget for metered AI providers to ${float(new):.2f}."
    if key == "providers.anthropic_api.enabled" and new is True:
        return ("Enables the metered Anthropic API. It stays blocked while zero-cost mode is on; when allowed, each "
                "request is billed to your API account.")
    if key == "providers.openai_compat.remote_is_free" and new is True:
        return "Declares a remote OpenAI-compatible server free of charge; SYNAPSE will stop treating it as metered."
    if key == "providers.claude_code.enabled" and new is True:
        return ("Enables Claude through the Claude Code CLI under your own Claude login. Questions and the notes "
                "used to answer them (only privacy classes you allow) are sent to Anthropic, and usage counts "
                "against your Claude plan's limits.")
    if key == "providers.claude_code.trust_unrecognised_login" and new is True:
        return ("Treats an unrecognised Claude Code login as a subscription login. If it is actually an API key, "
                "requests would be billed.")
    if key == "privacy.external_ai_allowed":
        widened = [p for p in new or [] if p not in (old or [])]
        if any(p not in PRIVACY_ORDER for p in new or []):
            raise ValueError("Unknown privacy class in privacy.external_ai_allowed")
        if widened:
            return ("Allows content classified as " + ", ".join(widened) + " to be sent to external AI providers.")
    if key == "privacy.phi_scan" and new is False:
        return "Turns off the scan for protected health information and other identifiers."
    if key == "server.allowed_hosts":
        added = [h for h in new or [] if h not in (old or [])]
        if added:
            return ("Accepts requests addressed to " + ", ".join(added) + ". Only add names that reach this computer "
                    "through a private network such as Tailscale.")
    if key == "server.public_base_url" and new:
        return f"Pairing links will point to {new}."
    if key == "research.auto_research" and new is True and old is False:
        return "Questions that need current information will be researched automatically using free public sources."
    if key == "nocturne.autonomy" and new == "within-approved" and old != "within-approved":
        return ("SYNAPSE will research follow-up questions it finds while researching (knowledge gaps) without "
                "asking you first, within the daily limits, using free public sources.")
    if key == "nocturne.local_models_only" and new is False and old is not False:
        return ("Background research may then use any provider the router allows, such as Claude through Claude "
                "Code (which counts against your Claude plan's limits), not only models on this computer.")
    if key in ("nocturne.max_requests_per_day", "nocturne.max_auto_tasks_per_day") and \
            float(new or 0) > float(old or 0):
        return f"Lets background research do more each day ({key.split('.')[-1].replace('_', ' ')}: {new})."
    if key == "privacy.keep_audio" and new is True:
        return "Voice recordings will be kept after transcription."
    if key == "voice.stt" and new == "browser" and old != "browser":
        return ("Uses the browser's speech recognition. Chrome sends your recordings to Google, and Safari may send "
                "them to Apple. Whisper on this computer keeps them local.")
    return None


def plan_changes(config: SynapseConfig, changes: dict[str, Any]) -> tuple[SynapseConfig, list[dict]]:
    """Validate changes and return (new config, confirmations needed). Raises ValueError/KeyError."""
    data = config.model_dump(mode="json")
    confirmations = []
    for key, value in changes.items():
        if not any(key == p.rstrip(".") or key.startswith(p) for p in EDITABLE_PREFIXES):
            raise PermissionError(f"'{key}' cannot be changed from the interface; use `synapse config set`.")
        if any(s in key.lower() for s in SECRET_LIKE) and not key.endswith("_secret"):
            raise PermissionError("Secrets are stored with the secret store, never in settings.")
        old = get_dotted(data, key)
        set_dotted(data, key, value)
        warning = review_change(key, old, value)
        if warning:
            confirmations.append({"key": key, "old": old, "new": value, "warning": warning})
    new_config = SynapseConfig.model_validate(data)
    if not _is_loopback(new_config.server.host) and _is_loopback(config.server.host):
        confirmations.append({"key": "server.host", "old": config.server.host, "new": new_config.server.host,
                              "warning": "Makes the server reachable from other computers on the network."})
    return new_config, confirmations


def change_fingerprint(changes: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(changes, sort_keys=True, default=str).encode()).hexdigest()[:32]


def public_config(config: SynapseConfig) -> dict:
    """Settings as shown to the interface (no secrets are ever stored in config, only secret *names*)."""
    return config.model_dump(mode="json")

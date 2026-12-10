"""SYNAPSE configuration (``<SYNAPSE_HOME>/config.json``).

Every safety-relevant default is conservative:

* the server listens on 127.0.0.1 only,
* zero-cost mode is ON (billable providers are blocked in code, not just hidden),
* every remote AI provider is disabled until the user enables it,
* private/restricted notes are never sent to external AI providers.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .paths import AppPaths, default_vault_path

PrivacyClass = Literal["public", "personal", "private", "academic-confidential", "restricted"]
PRIVACY_ORDER = ["public", "personal", "private", "academic-confidential", "restricted"]


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    # Extra Host header values accepted (e.g. "my-pc.tail1234.ts.net"). Protects against DNS rebinding.
    allowed_hosts: list[str] = Field(default_factory=list)
    public_base_url: str | None = None  # e.g. https://my-pc.tail1234.ts.net (shown in pairing UI)
    open_browser: bool = True
    session_days: int = 90  # lifetime of device tokens before re-pairing is required


class VaultConfig(BaseModel):
    path: str = Field(default_factory=lambda: str(default_vault_path()))
    attachments_in_vault: bool = True
    # "lazy": add an `id` to a hand-written note only when SYNAPSE needs to modify it.
    assign_ids: Literal["lazy", "always", "never"] = "lazy"
    watch: bool = True
    poll_interval_seconds: float = 4.0
    history_versions: int = 50
    history_days: int = 365
    trash_days: int = 30
    # Folder names never indexed as knowledge (templates are not knowledge; dot-folders are skipped too).
    ignore: list[str] = Field(default_factory=lambda: [".obsidian", ".trash", ".git", ".synapse", "node_modules",
                                                       "11 - Templates"])


class PrivacyConfig(BaseModel):
    default_privacy: PrivacyClass = "personal"
    default_document_privacy: PrivacyClass = "private"
    # Privacy classes whose content may be sent to external AI providers (Claude etc.).
    external_ai_allowed: list[PrivacyClass] = Field(default_factory=lambda: ["public", "personal"])
    # Scan documents and prompts for likely protected health information / identifiers.
    phi_scan: bool = True
    keep_audio: bool = False
    # Optional contact email some scholarly APIs request in their User-Agent. Empty by default.
    contact_email: str = ""


class CostConfig(BaseModel):
    zero_cost_mode: bool = True
    # Budget for metered providers (Anthropic API). Only meaningful when zero_cost_mode is False.
    metered_monthly_budget_usd: float = 0.0
    # Self-imposed caps for the Claude Code CLI provider (uses your Claude plan, never an API key
    # in zero-cost mode). "equivalent" cost is the API-price estimate the CLI reports.
    claude_code_monthly_equivalent_cap_usd: float = 15.0
    claude_code_daily_call_cap: int = 60


class OllamaConfig(BaseModel):
    enabled: bool = True
    base_url: str = "http://127.0.0.1:11434"
    chat_model: str = ""   # e.g. "qwen3:8b" - chosen by `synapse doctor` from your hardware
    light_model: str = ""  # optional smaller model for tagging/classification
    embed_model: str = ""  # e.g. "nomic-embed-text"
    timeout_seconds: float = 180.0
    num_ctx: int = 8192


class OpenAICompatConfig(BaseModel):
    """Any OpenAI-compatible server (llama.cpp server, LM Studio, vLLM...)."""

    enabled: bool = False
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = ""
    api_key_secret: str = ""  # name of a secret in the secret store (never the key itself)
    timeout_seconds: float = 180.0
    # A server that is not on this computer/LAN is assumed to bill per token (and is blocked in
    # zero-cost mode) unless you declare it free here.
    remote_is_free: bool = False


class ClaudeCodeConfig(BaseModel):
    """Claude through the official Claude Code CLI under your own Claude login."""

    enabled: bool = False
    command: str = "claude"
    model: str = ""  # empty = your Claude Code default; aliases like "sonnet" or "opus" work
    timeout_seconds: float = 300.0
    # SYNAPSE only treats Claude Code as cost-free when `claude auth status` reports a Claude
    # subscription login. Set this only if your subscription login is reported in an unrecognised way.
    trust_unrecognised_login: bool = False


class AnthropicAPIConfig(BaseModel):
    """Metered Claude API. Disabled by default and blocked while zero-cost mode is on."""

    enabled: bool = False
    model: str = "claude-opus-5-5"
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    max_tokens: int = 8000
    api_key_secret: str = "anthropic_api_key"


class RoutingConfig(BaseModel):
    """Ordered provider preferences per task tier. SENTINEL filters these at call time."""

    light: list[str] = Field(default_factory=lambda: ["ollama", "openai_compat", "extractive"])
    standard: list[str] = Field(
        default_factory=lambda: ["ollama", "openai_compat", "claude_code", "anthropic_api", "extractive"]
    )
    advanced: list[str] = Field(
        default_factory=lambda: ["claude_code", "anthropic_api", "ollama", "openai_compat", "extractive"]
    )


class ProvidersConfig(BaseModel):
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    openai_compat: OpenAICompatConfig = Field(default_factory=OpenAICompatConfig)
    claude_code: ClaudeCodeConfig = Field(default_factory=ClaudeCodeConfig)
    anthropic_api: AnthropicAPIConfig = Field(default_factory=AnthropicAPIConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)


class EmbeddingConfig(BaseModel):
    provider: Literal["auto", "hash", "ollama", "model2vec", "sentence_transformers", "fastembed"] = "auto"
    model: str = ""
    batch_size: int = 32


class ResearchConfig(BaseModel):
    sources: list[str] = Field(
        default_factory=lambda: [
            "europepmc", "pubmed", "openalex", "crossref", "arxiv", "semanticscholar",
            "clinicaltrials", "wikipedia", "openfda", "searxng",
        ]
    )
    max_results_per_source: int = 8
    default_mode: str = "standard"
    # When a non-private question needs current information, research it automatically.
    auto_research: bool = True
    respect_robots_txt: bool = True
    timeout_seconds: float = 20.0
    cache_ttl_hours: int = 168
    searxng_url: str = ""  # optional self-hosted metasearch, e.g. http://127.0.0.1:8888
    openalex_api_key_secret: str = "openalex_api_key"
    ncbi_api_key_secret: str = "ncbi_api_key"
    semantic_scholar_api_key_secret: str = "semantic_scholar_api_key"
    full_text_open_access: bool = True  # fetch open-access full text (Europe PMC) in deep modes


class CortexConfig(BaseModel):
    """Scientific reasoning (CORTEX): how claims are checked and how much work a question gets."""
    # Check every new AI-written claim against the text of the sources it cites (local text matching, no cost).
    verify_claims: bool = True
    # Ask a model to re-read the passages SYNAPSE found: "off", "background" (research tasks only) or "always"
    # (also while you wait for an answer). It never adds cost in zero-cost mode: the router enforces that.
    model_verification: Literal["off", "background", "always"] = "background"
    # How much of the research workflow a question gets: "auto" picks by the question and the available model.
    reasoning: Literal["auto", "quick", "standard", "deep"] = "auto"


class VoiceConfig(BaseModel):
    enabled: bool = True
    stt: Literal["auto", "whisper", "browser", "off"] = "auto"
    whisper_model: str = "base"
    whisper_device: str = "auto"
    tts: Literal["browser", "piper", "off"] = "browser"
    piper_command: str = "piper"
    piper_voice: str = ""


class BackupConfig(BaseModel):
    enabled: bool = True
    directory: str = ""  # default: <SYNAPSE_HOME>/backups
    interval_hours: float = 24.0
    keep_recent_hours: float = 48.0  # every snapshot this recent is kept (e.g. safety copies taken before a restore)
    keep_daily: int = 7
    keep_weekly: int = 6
    keep_monthly: int = 12


class LearningConfig(BaseModel):
    default_level: Literal["beginner", "undergraduate", "graduate", "professional", "specialist"] = "graduate"


class McpConfig(BaseModel):
    """SYNAPSE as an MCP server for Claude Desktop / Claude Code. What it may share follows
    privacy.external_ai_allowed, because Claude is an external AI provider."""
    allow_writes: bool = True     # additive only: new notes, claims, relationships, questions, project entries
    allow_research: bool = True   # free public scholarly sources, rate-limited


class UIConfig(BaseModel):
    reduced_motion: bool = False
    graph_max_nodes: int = 6000


class SynapseConfig(BaseModel):
    version: int = 1
    server: ServerConfig = Field(default_factory=ServerConfig)
    vault: VaultConfig = Field(default_factory=VaultConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    cost: CostConfig = Field(default_factory=CostConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    embeddings: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    cortex: CortexConfig = Field(default_factory=CortexConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    learning: LearningConfig = Field(default_factory=LearningConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    ui: UIConfig = Field(default_factory=UIConfig)

    @property
    def vault_path(self) -> Path:
        return Path(self.vault.path).expanduser()


def load_config(paths: AppPaths) -> SynapseConfig:
    cfg = SynapseConfig()
    if paths.config_file.exists():
        data = json.loads(paths.config_file.read_text(encoding="utf-8"))
        cfg = SynapseConfig.model_validate(data)
    # Environment overrides (handy for tests and portable installs)
    if os.environ.get("SYNAPSE_VAULT"):
        cfg.vault.path = os.environ["SYNAPSE_VAULT"]
    if os.environ.get("SYNAPSE_PORT"):
        cfg.server.port = int(os.environ["SYNAPSE_PORT"])
    return cfg


def save_config(paths: AppPaths, cfg: SynapseConfig) -> None:
    paths.home.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg.model_dump(mode="json"), indent=2, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".json", dir=str(paths.home))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, paths.config_file)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def privacy_rank(value: str | None) -> int:
    try:
        return PRIVACY_ORDER.index(value or "personal")
    except ValueError:
        return PRIVACY_ORDER.index("private")  # unknown labels are treated conservatively

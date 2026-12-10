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
    # Accept requests for this computer's own Tailscale name (read from Tailscale, refreshed every 2 minutes).
    trust_tailscale_name: bool = True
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


class NocturneConfig(BaseModel):
    """NOCTURNE: research that runs on its own while SYNAPSE is running, within the limits set here.

    Nothing starts that you did not ask for or approve. ``autonomy`` decides what SYNAPSE may start itself:
    "submitted" runs the tasks you submit (and the sub-tasks they are split into); "within-approved" also runs
    knowledge-gap tasks found while working on a task you approved, inside that task's limits; "off" starts
    nothing on its own (Run now still works). Every outside request still goes through the research client's
    rate limits and outbound-activity log, and every model call through the zero-cost router.
    """
    enabled: bool = True
    autonomy: Literal["off", "submitted", "within-approved"] = "submitted"
    # When background and deep research may run. The interactive queue runs whenever SYNAPSE is running.
    schedule: Literal["always", "overnight", "weekends", "custom"] = "always"
    window_start: str = Field(default="22:00", pattern=r"^\d{2}:\d{2}$")  # local time (overnight and custom)
    window_end: str = Field(default="07:00", pattern=r"^\d{2}:\d{2}$")
    days: list[int] = Field(default_factory=lambda: list(range(7)))  # 0 = Monday (custom)
    only_when_idle: bool = False
    idle_minutes: int = Field(default=10, ge=1, le=240)
    only_on_ac_power: bool = True
    pause_when_fullscreen: bool = True  # full-screen games and presentations (Windows)
    # Document imports (the "ingest" queue) run whenever the computer allows, not only in the research window.
    imports_follow_schedule: bool = False
    max_cpu_percent: int = Field(default=70, ge=10, le=100)
    max_memory_percent: int = Field(default=85, ge=20, le=100)
    max_gpu_percent: int = Field(default=40, ge=0, le=100)
    max_gpu_temperature_c: int = Field(default=83, ge=40, le=100)
    # Limits that stop research from running away
    max_depth: int = Field(default=2, ge=0, le=5)
    max_subtasks: int = Field(default=8, ge=0, le=40)
    max_auto_tasks_per_day: int = Field(default=20, ge=0, le=500)
    max_minutes_per_task: int = Field(default=30, ge=1, le=1440)
    max_requests_per_task: int = Field(default=150, ge=0, le=5000)
    max_requests_per_day: int = Field(default=1500, ge=0, le=50000)
    max_model_calls_per_task: int = Field(default=40, ge=0, le=2000)
    max_new_notes_per_day: int = Field(default=300, ge=0, le=20000)
    max_storage_mb_per_day: int = Field(default=200, ge=1, le=100000)
    cooldown_days: int = Field(default=14, ge=0, le=365)
    max_attempts: int = Field(default=3, ge=1, le=10)
    # Background research uses only models on this computer (Ollama and other local servers), so it never uses
    # your Claude plan's limits. Switch off to let it use any provider the router allows.
    local_models_only: bool = True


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


class IngestConfig(BaseModel):
    """Limits for archives, folders and batches of files, and the slower analysis that follows a quick first pass."""
    max_files: int = 2000                 # files in one archive, folder or batch
    max_total_mb: int = 2048              # their total (uncompressed) size
    max_compression_ratio: float = 200.0  # an archive member may expand at most this much (zip bombs)
    min_free_mb: int = 1024               # always leave this much free disk space in the SYNAPSE folder
    analyze_later: bool = True            # queue the slower pass as a background research task


class LibraryConfig(BaseModel):
    """Large documents (textbooks, long reports, book-length PDFs and EPUBs).

    They are uploaded in resumable pieces or imported from a folder on this computer, then read a few pages at a
    time by a separate low-priority process in the document-import queue, so SYNAPSE stays responsive. Their pages
    are searchable one by one with their original page numbers; the vault gets one note per book with its details,
    contents and how to cite it, not a copy of the full text.
    """
    large_file_mb: int = Field(default=32, ge=1, le=200)       # PDFs and EPUBs larger than this go to the library
    large_pages: int = Field(default=300, ge=20, le=5000)      # ... and PDFs with more pages than this
    max_document_gb: float = Field(default=4.0, ge=0.1, le=64.0)
    max_storage_gb: float = Field(default=250.0, ge=1.0, le=100000.0)  # originals SYNAPSE keeps, plus the page index
    min_free_gb: float = Field(default=5.0, ge=0.5, le=1000.0)  # never fill the disk beyond this
    chunk_mb: int = Field(default=8, ge=1, le=64)               # size of one upload piece
    upload_expiry_days: int = Field(default=7, ge=1, le=60)     # unfinished uploads are removed after this
    max_active_uploads: int = Field(default=4, ge=1, le=32)     # unfinished uploads per device
    worker_memory_mb: int = Field(default=1024, ge=128, le=16384)  # the reading process is restarted above this
    pages_per_step: int = Field(default=20, ge=1, le=200)       # pages read between checkpoints
    step_timeout_s: int = Field(default=180, ge=10, le=3600)    # longest wait for one step
    restart_worker_pages: int = Field(default=400, ge=20, le=100000)  # fresh reading process after this many pages
    ocr_scanned_pages: bool = True       # pages without a text layer are read with Tesseract when it is installed
    import_folders: list[str] = Field(default_factory=list)    # folders other devices may import from (admin only)
    include_originals_in_backups: bool = False  # library originals are large; they stay in place by default
    in_process: bool = False             # read in this process (tests; computers that cannot start a process)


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
    nocturne: NocturneConfig = Field(default_factory=NocturneConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    backup: BackupConfig = Field(default_factory=BackupConfig)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    library: LibraryConfig = Field(default_factory=LibraryConfig)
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
